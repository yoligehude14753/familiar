"""排队列表（T-019，docs/design/chat-queue.md）：回复进行中发的话排着、正在跑的那一轮看不到；拖动、编辑、删除、立即发送、移到新旁聊；
停止后排着的下一条接上（R3-02）。假后端：第一轮停在模型调用里，等测试放行。"""
import asyncio
import json
from contextlib import contextmanager

import pytest

from pam.store.events import CHAT_QUEUE_UPDATED, DELTA_MESSAGE_START
from pam.entry.rpc import Rpc


def _last_user(messages) -> str:
    for m in reversed(messages):
        if m["role"] == "user":
            c = m["content"]
            return c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
    return ""


class Gate:
    """第一轮（正文含 first）卡在模型调用里，直到 release()；记下每次聊天调用模型时最后一条用户消息。"""

    def __init__(self, fake_llm, first: str):
        self.ev = asyncio.Event()
        self.entered = asyncio.Event()
        self.asked: list[str] = []
        self.seen: list[list] = []
        self.first = first

        async def hook(messages):
            if not any(m["role"] == "system" for m in messages):
                return
            last = _last_user(messages)
            self.asked.append(last)
            self.seen.append(messages)
            if self.first in last and not self.ev.is_set():
                self.entered.set()
                await self.ev.wait()
        fake_llm.hook = hook

    def release(self):
        self.ev.set()


async def _idle(app, sid="main", rounds=400):
    for _ in range(rounds):
        await asyncio.sleep(0.01)
        if not app.agent.busy(sid) and not app.agent.queue.waiting_ids(sid):
            return
    raise AssertionError("会话一直没空下来")


def _events(app, kind):
    out = []
    app.bus._observers.append(lambda ev: out.append(ev["payload"]) if ev.get("event") == kind else None)
    return out


async def _start(app, fake_llm, first="第一件"):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    gate = Gate(fake_llm, first)
    await r.call("chat.stream", {"text": first})
    await asyncio.wait_for(gate.entered.wait(), 5)
    return r, gate


def _answered(gate, *texts):
    """各句开轮的先后（只看第一次出现在最后一条用户消息里的位置）"""
    order = []
    for a in gate.asked:
        for t in texts:
            if t in a and t not in order:
                order.append(t)
    return order


async def test_sent_while_busy_is_queued_hidden_from_running_turn_then_answered(app, fake_llm):
    starts = _events(app, DELTA_MESSAGE_START)
    queues = _events(app, CHAT_QUEUE_UPDATED)
    r, gate = await _start(app, fake_llm)
    ack = await r.call("chat.stream", {"text": "顺便看下天气"})
    assert ack["queued"] is True
    mid = ack["message_id"]
    assert any(s.get("message_id") == mid and s.get("queued") for s in starts)
    assert queues[-1]["items"] == [{"message_id": mid, "text": "顺便看下天气", "delivery": "queue"}]
    h = await r.call("chat.history", {})
    assert mid not in [m["message_id"] for m in h["messages"]] and [q["message_id"] for q in h["queue"]] == [mid]
    gate.release()
    await _idle(app)
    # 第一轮的每一步都没看到排着的那句；轮到时单独回它，并挪到聊天末尾
    assert all("顺便看下天气" not in json.dumps(m, ensure_ascii=False) for m in gate.seen[0])
    assert _answered(gate, "第一件", "顺便看下天气") == ["第一件", "顺便看下天气"]
    assert any(s.get("message_id") == mid and s.get("dequeued") for s in starts)
    msgs = (await r.call("chat.history", {}))["messages"]
    users = [m["text"] for m in msgs if m["role"] == "user"]
    assert users == ["第一件", "顺便看下天气"] and msgs[-1]["role"] == "assistant"
    assert (await r.call("chat.queue.list", {}))["items"] == []


async def test_reorder_changes_send_order(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    a = (await r.call("chat.stream", {"text": "甲"}))["message_id"]
    b = (await r.call("chat.stream", {"text": "乙"}))["message_id"]
    c = (await r.call("chat.stream", {"text": "丙"}))["message_id"]
    res = await r.call("chat.queue.reorder", {"message_ids": [c, a]})
    assert [x["message_id"] for x in res["items"]] == [c, b, a]
    gate.release()
    await _idle(app)
    assert _answered(gate, "甲", "乙", "丙") == ["丙", "乙", "甲"]


async def test_save_replaces_queued_message_without_changing_order(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    a = (await r.call("chat.stream", {"text": "原来的话"}))["message_id"]
    b = (await r.call("chat.stream", {"text": "后面那句"}))["message_id"]
    before = app.agent.queue.queued_row(a)
    res = await r.call("chat.queue.edit", {"message_id": a, "text": "改过的话"})
    assert res["items"] == [{"message_id": a, "text": "改过的话", "delivery": "queue"},
                            {"message_id": b, "text": "后面那句", "delivery": "queue"}]
    after = app.agent.queue.queued_row(a)
    assert {k: v for k, v in before.items() if k != "text"} == {k: v for k, v in after.items() if k != "text"}
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (a,))["content"] == "改过的话"
    gate.release()
    await _idle(app)
    assert _answered(gate, "改过的话", "后面那句") == ["改过的话", "后面那句"]
    assert not any("原来的话" in x for x in gate.asked)


@pytest.mark.parametrize("editing", [True, False])
async def test_legacy_edit_toggle_is_rejected_without_holding_queue(app, fake_llm, editing):
    r, gate = await _start(app, fake_llm)
    a = (await r.call("chat.stream", {"text": "原来的话"}))["message_id"]
    await r.call("chat.stream", {"text": "后面那句"})
    with pytest.raises(Exception) as error:
        await r.call("chat.queue.edit", {"message_id": a, "editing": editing})
    assert error.value.code == "bad_request"
    assert "不支持暂停" in str(error.value)
    gate.release()
    await _idle(app)
    assert _answered(gate, "原来的话", "后面那句") == ["原来的话", "后面那句"]


def _queued_for_edit(app, monkeypatch, *, steer=False):
    queue = app.agent.queue
    monkeypatch.setattr(queue, "open", lambda sid: None)
    sid = app.session_store.main_session_id()
    mid = "queued_edit_test"
    meta = {"attachments": [{"file_id": "old", "name": "old.txt", "mime": "text/plain", "size": 3, "kind": "file"}], "credential_masked": True, "client_tz": "UTC", "source": "test"}
    with app.db.write() as c:
        queue.queue_input_tx(c, sid, "原文", meta, None, mid,
                             run={"queued": True, "steer": steer, "extra_system": "context"}, queued=True)
    return queue, sid, mid


def _before_next_write(db, monkeypatch, action):
    """在竞争操作拿到事务之前，先让另一方完成事务；验证两种领取路径的先后。"""
    write = db.write
    pending = True

    @contextmanager
    def interleave():
        nonlocal pending
        if pending:
            pending = False
            action()
        with write() as c:
            yield c

    monkeypatch.setattr(db, "write", interleave)


@pytest.mark.parametrize("steer", [False, True])
def test_save_wins_transaction_consumer_reads_new_snapshot(app, monkeypatch, steer):
    queue, sid, mid = _queued_for_edit(app, monkeypatch, steer=steer)
    before = queue.queued_row(mid)
    old_message = app.db.one("SELECT * FROM messages WHERE message_id=?", (mid,))
    queue.annotate(mid, queue_only="keep")
    _before_next_write(app.db, monkeypatch, lambda: queue.queue_edit(mid, "新文", {}))
    rows = queue.claim_steers(sid) if steer else [queue._take_input(sid)]
    assert len(rows) == 1 and rows[0]["text"] == "新文"
    assert rows[0]["message_id"] == mid and rows[0]["created_at"] == before["created_at"]
    assert rows[0]["reply_target"] == before["reply_target"]
    meta = json.loads(rows[0]["meta"])
    assert json.loads(rows[0]["run"]) == json.loads(before["run"])
    assert "_run" not in meta
    assert meta["queue_only"] == "keep" and meta["client_tz"] == "UTC"
    assert "attachments" not in meta and "credential_masked" not in meta
    message = app.db.one("SELECT * FROM messages WHERE message_id=?", (mid,))
    assert message["content"] == "新文"
    # 开轮领取时 reallocate_seq 会把排队输入挪到此刻（created_at 只往前推，不能倒退）
    assert message["created_at"] >= old_message["created_at"]
    assert json.loads(message["meta"]) == {"client_tz": "UTC", "source": "test"}


@pytest.mark.parametrize("steer", [False, True])
async def test_claim_wins_transaction_save_rejected_and_original_unchanged(app, monkeypatch, steer):
    queue, sid, mid = _queued_for_edit(app, monkeypatch, steer=steer)
    _before_next_write(app.db, monkeypatch, lambda: queue.claim_steers(sid) if steer else queue._take_input(sid))
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    with pytest.raises(Exception) as error:
        await r.call("chat.queue.edit", {"message_id": mid, "text": "来迟的修改"})
    assert error.value.code == "not_found"
    assert "已经开始处理或已移除" in str(error.value)
    assert app.db.one("SELECT text FROM hybrid_inputs WHERE message_id=?", (mid,))["text"] == "原文"
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "原文"


def test_save_rolls_back_both_tables_when_message_write_fails(app, monkeypatch):
    queue, sid, mid = _queued_for_edit(app, monkeypatch)
    before = queue.queued_row(mid)
    def fail(*args, **kwargs):
        raise RuntimeError("message write failed")
    monkeypatch.setattr(app.session_store, "message_patch", fail)
    with pytest.raises(RuntimeError, match="message write failed"):
        queue.queue_edit(mid, "新文", {})
    assert queue.queued_row(mid) == before
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "原文"


def test_save_without_conditional_update_rolls_back(app, monkeypatch):
    queue, sid, mid = _queued_for_edit(app, monkeypatch)
    before = queue.queued_row(mid)
    with app.db.write() as c:
        c.execute("CREATE TEMP TRIGGER refuse_edit BEFORE UPDATE OF text ON hybrid_inputs BEGIN SELECT RAISE(IGNORE); END")
    with pytest.raises(KeyError, match="改动未保存"):
        queue.queue_edit(mid, "不能写进去", {})
    assert queue.queued_row(mid) == before
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "原文"


async def test_send_now_stops_current_turn_and_sends_that_one_first(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    await r.call("chat.stream", {"text": "排第一"})
    b = (await r.call("chat.stream", {"text": "马上要"}))["message_id"]
    res = await r.call("chat.queue.send_now", {"message_id": b})
    assert res == {"session_id": "main", "message_id": b}
    await _idle(app)
    assert _answered(gate, "第一件", "马上要", "排第一") == ["第一件", "马上要", "排第一"]
    first = app.db.one("SELECT meta FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at LIMIT 1")
    assert first is None or json.loads(first["meta"] or "{}").get("status") != "done"  # 第一轮是被停下的，没写完


async def test_stop_then_next_queued_continues(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    await r.call("chat.stream", {"text": "下一条"})
    await r.call("chat.cancel", {"session_id": "main"})
    await _idle(app)
    assert _answered(gate, "第一件", "下一条") == ["第一件", "下一条"]


async def test_delete_queued_drops_it(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    a = (await r.call("chat.stream", {"text": "不要了"}))["message_id"]
    await r.call("messages.delete", {"message_id": a})
    assert (await r.call("chat.queue.list", {}))["items"] == []
    gate.release()
    await _idle(app)
    assert not any("不要了" in x for x in gate.asked)


async def test_move_to_new_side_chat(app, fake_llm):
    r, gate = await _start(app, fake_llm)
    a = (await r.call("chat.stream", {"text": "这件单独聊"}))["message_id"]
    res = await r.call("chat.queue.to_side", {"message_id": a})
    assert res["from_session_id"] == "main" and res["session_id"] != "main" and res["title"]
    assert app.session_store.session(res["session_id"])["kind"] == "side"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (a,)) is None
    gate.release()
    await _idle(app)
    await _idle(app, res["session_id"])
    side = app.db.all("SELECT content FROM messages WHERE session_id=? AND role='user'", (res["session_id"],))
    assert [x["content"] for x in side] == ["这件单独聊"]
    assert not any("这件单独聊" in json.dumps(m, ensure_ascii=False) for call in gate.seen for m in call if "第一件" in _last_user(call))


async def test_queue_ops_on_unknown_message(app, fake_llm):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    for m, p in (("chat.queue.send_now", {}), ("chat.queue.to_side", {}), ("chat.queue.edit", {"text": "改文"})):
        try:
            await r.call(m, {"message_id": "msg_nope", **p})
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "code", None) == "not_found"
        else:
            raise AssertionError(m)


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
