# 买票体验提速（11-20 买机票测试，plan/tasks/买机票等待与主动消息.md）：
#   ① 手机任务「起手没进展」短看门狗 + 重连 / 同对话后一件被挡时对账 + 后台任务自己的总时长；
#   ② 批准付款后先即时回一句 + 操作器提示词前缀稳定（用户中途说话不让整段规则缓存失配）；
#   ③ 买票期间无关主动卡静默入队、两路短信合并、付款交接只出一条；
#   ④ 同类摄入同时在办的上限（一次放出一串写库的活会抢同一把写锁）。
# 每条都是「去掉对应修复就变红」的行为测试。跑：uv run pytest tests/test_purchase_latency.py --basetemp=<目录>
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json
import os
import time

import pytest

from pam.base.tool_api import ToolContext
from pam.initiative import proactive_events
from pam.jobs import admission
from pam.phone import phone_center, phone_tasks, phone_use, phone_vision

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy  # noqa: F401
from test_task_gate import best4_friends2, gate  # noqa: F401



@pytest.fixture(autouse=True)
def _fresh_acks():
    phone_use.ACKED.clear()


async def _hang(ph, params):
    await asyncio.Event().wait()


async def _done(ph, params):
    return done("好了")


class Lost(Phone):
    """前 lose[关键字] 次 phone.task 请求「丢在断线里」：手机没收到（不进 running、没有进展、也不回包），之后的照常。"""

    def __init__(self, *a, lose=None, **kw):
        super().__init__(*a, **kw)
        self.lose = dict(lose or {})
        self.seen: dict[str, int] = {}

    async def invoke(self, node_id, command, params, **kw):
        if command == "phone.task":
            key = next((k for k in self.lose if k in params["goal"]), None)
            if key is not None:
                self.seen[key] = self.seen.get(key, 0) + 1
                if self.seen[key] <= self.lose[key]:
                    self.calls.append((command, dict(params)))
                    await asyncio.Event().wait()
        return await super().invoke(node_id, command, params, **kw)


def _phone(on, monkeypatch, scripts, lose=None):
    ph = Lost(rpc(on), scripts, cmds=NEW, lose=lose)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "STOP_GRACE_S", 0.05)
    return ph


def _fast(monkeypatch, start=0.3, stall=600.0):
    monkeypatch.setattr(phone_use, "_start_stall_s", lambda: start)
    monkeypatch.setattr(phone_use, "STALL_S", stall)
    monkeypatch.setattr(phone_use, "STALL_TICK_S", 0.03)
    monkeypatch.setattr(phone_use, "RECONNECT_GRACE_S", 0.0)


async def _run(on, goal, sid="main", origin="chat"):
    out = await use(on)(on, ToolContext(session_id=sid, origin=origin, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal})
    return phone_use._by_id(out["run_id"])


# ---------- ① 起手短看门狗 ----------
async def test_lost_start_is_resent_after_the_short_watchdog_not_six_minutes(on, monkeypatch):
    ph = _phone(on, monkeypatch, {"时钟": _done}, lose={"时钟": 1})
    _fast(monkeypatch)
    run = await _run(on, "时钟定个闹钟")
    assert await until(lambda: run.terminal, n=1500)
    assert run.resends == 1 and (run.result or {}).get("outcome") == "done"
    assert len([c for c in ph.calls if c[0] == "phone.task"]) == 2  # 同一件重发了一次（不是新开一件）
    assert {c[1]["run_id"] for c in ph.calls if c[0] == "phone.task"} == {run.run_id}


async def test_start_lost_twice_is_failed_as_not_started_and_frees_the_phone(on, monkeypatch):
    ph = _phone(on, monkeypatch, {"时钟": _done}, lose={"时钟": 99})
    _fast(monkeypatch)
    run = await _run(on, "时钟定个闹钟")
    assert await until(lambda: run.terminal, n=1500)
    assert run.result["not_started"] is True and run.result["outcome"] == "failed" and "没有接到" in run.result["message"]
    assert not run.result.get("stuck")  # 不是「6 分钟没进展」那条路收的
    assert await until(lambda: any(c[0] == "phone.task.cancel" and c[1].get("force") for c in ph.calls), n=1500)  # 照样让手机强制收屏（它也许只是晚到）


async def test_a_started_but_silent_run_is_left_to_the_slow_watchdog(on, monkeypatch):
    """手机说它有这件（已经开工、只是第一步慢）：起手看门狗不收它，只记已确认。"""
    _phone(on, monkeypatch, {"时钟": _hang})
    _fast(monkeypatch)
    run = await _run(on, "时钟定个闹钟")
    assert await until(lambda: run.confirmed, n=1500)
    await asyncio.sleep(0.4)
    assert not run.terminal and run.resends == 0


async def test_zero_progress_head_does_not_block_the_follow_up(on, monkeypatch):
    """同对话前一件手机没确认开工（零进展）：后一件（用户明说要做的）进来时先对账、收掉前一件，不排到 6 分钟看门狗之后（11-20 排了 155 秒）。"""
    ph = _phone(on, monkeypatch, {"时钟": _done, "淘宝": _done}, lose={"时钟": 99})
    _fast(monkeypatch, start=600.0)  # 短看门狗自己到不了点：这里只验「被挡住的后一件」触发的对账
    monkeypatch.setattr(phone_use, "START_GRACE_S", 0.1)
    head = await _run(on, "时钟定个闹钟")
    nxt = await _run(on, "淘宝看物流")
    assert nxt.phase == phone_center.QUEUED
    assert await until(lambda: head.terminal, n=1500)
    assert head.result["not_started"] is True
    assert await until(lambda: any(c[0] == "phone.task" and "淘宝" in c[1]["goal"] for c in ph.calls), n=1500)
    assert await until(lambda: nxt.terminal, n=1500)
    assert (nxt.result or {}).get("outcome") == "done"


async def test_zero_progress_head_that_the_phone_does_know_keeps_its_place(on, monkeypatch):
    """反面：前一件手机确实在做（只是还没报第一步）：后一件照旧排在后面，不误收。"""
    _phone(on, monkeypatch, {"时钟": _hang, "淘宝": _done})
    _fast(monkeypatch, start=600.0)
    monkeypatch.setattr(phone_use, "START_GRACE_S", 0.1)
    head = await _run(on, "时钟定个闹钟")
    nxt = await _run(on, "淘宝看物流")
    await asyncio.sleep(0.6)
    assert not head.terminal and head.confirmed and nxt.phase == phone_center.QUEUED


async def test_reconnect_reconciles_unconfirmed_runs(on, monkeypatch):
    """手机重连（不是 Core 重启后第一次）：派出去还没进展、手机说没有的任务当场重发，不等短看门狗。"""
    ph = _phone(on, monkeypatch, {"时钟": _done}, lose={"时钟": 1})
    _fast(monkeypatch, start=600.0)
    phone_use._SEEN_NODES.add("phone-1")
    run = await _run(on, "时钟定个闹钟")
    assert await until(lambda: run.job is not None)
    phone_use.on_node_registered(on, "phone-1", [{"name": c} for c in NEW])
    assert await until(lambda: run.terminal, n=1500)
    assert run.resends == 1 and (run.result or {}).get("outcome") == "done"
    assert len([c for c in ph.calls if c[0] == "phone.task"]) == 2


async def test_background_run_has_its_own_total_timeout(on, monkeypatch):
    """后台来源（定时 / 主动）的手机任务总时长有上限（11-20 prun_943c 挂了 35 分钟）；用户交办的同样挂着不被它收。"""
    _phone(on, monkeypatch, {"巡视": _hang, "买票": _hang})
    _fast(monkeypatch, start=600.0)
    monkeypatch.setattr(phone_use, "_background_max_s", lambda: 0.3)
    bgrun = await _run(on, "巡视订单", sid="ses_job", origin="schedule")
    mine = await _run(on, "买票", sid="main", origin="chat")
    assert await until(lambda: bgrun.terminal, n=1500)
    assert "后台手机任务" in bgrun.result["message"] and bgrun.result["outcome"] == "failed"
    assert not mine.terminal


# ---------- ② 批准后的即时回应 + 提示词前缀稳定 ----------
def _payment_card(app, run_id, status="approved"):
    card = {"kind": "payment", "phone_run": run_id, "amount_warn_only": True}
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,card,scope,status,created_at,session_id,origin) VALUES(?,?,?,?,?,?,?,?,?)",
                  ("apr_t1", "phone.task.tap", "{}", json.dumps(card), "{}", status, 1.0, "main", "chat"))


async def test_approving_a_phone_payment_card_replies_immediately(on, monkeypatch):
    _phone(on, monkeypatch, {"买票": _hang})
    _fast(monkeypatch, start=600.0)
    run = await _run(on, "买票")
    _payment_card(on, run.run_id)
    mid = phone_use.ack_approved(on, "apr_t1")
    assert mid is not None
    row = on.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
    assert row["content"] == "已批准，手机在点。" and json.loads(row["meta"])["phone_kind"] == "approved"
    assert phone_use.ack_approved(on, "apr_t1") is None  # 一张卡只回一次


async def test_deciding_a_pending_payment_card_goes_through_the_immediate_reply(on, monkeypatch):
    """走真正的落库入口（approval_decide.apply）：批准的这一刻就回，不经模型。"""
    from pam.tasking import approval_decide

    _phone(on, monkeypatch, {"买票": _hang})
    _fast(monkeypatch, start=600.0)
    run = await _run(on, "买票")
    _payment_card(on, run.run_id, status="pending")
    approval_decide.apply(on, "apr_t1", {"decision": "allow_once"})
    rows = [r for r in on.db.all("SELECT meta FROM messages WHERE session_id='main'") if "approved" in (r["meta"] or "")]
    assert len(rows) == 1


async def test_no_ack_for_denied_or_non_phone_or_ended(on, monkeypatch):
    _phone(on, monkeypatch, {"买票": _hang})
    _fast(monkeypatch, start=600.0)
    run = await _run(on, "买票")
    _payment_card(on, run.run_id, status="denied")
    assert phone_use.ack_approved(on, "apr_t1") is None
    with on.db.write() as c:
        c.execute("UPDATE approvals SET status='approved' WHERE approval_id='apr_t1'")
        c.execute("UPDATE approvals SET card=? WHERE approval_id='apr_t1'", (json.dumps({"kind": "payment"}),))
    assert phone_use.ack_approved(on, "apr_t1") is None  # 不是手机任务在等的卡


def test_system_prompt_prefix_is_stable_when_task_or_said_changes():
    """前缀缓存按开头逐字匹配：规则 + 回复格式放最前，用户中途说话 / 换任务只动后面（11-20 批准后重看屏 cached_tok=0）。"""
    fixed = phone_vision.RULES + "\n\n" + phone_vision.PROTOCOL
    a = phone_vision.system_prompt("买北京到三亚的票", "携程", ["不付款"], "中文", said="\n\n## 用户中途说的话\n- 确认付款")
    b = phone_vision.system_prompt("买北京到三亚的票", "携程", ["不付款"], "中文", said="")
    c = phone_vision.system_prompt("看订单", None, [], None)
    for x in (a, b, c):
        assert fixed in x
    ia, ib, ic = (x.index(fixed) for x in (a, b, c))
    assert ia == ib == ic  # 规则前面没有任何随任务 / 用户的话变的内容
    common = len(os.path.commonprefix([a, b]))
    assert common >= ia + len(fixed)  # 用户的话出现之前，整段规则已经逐字相同
    assert a.index("## 任务") > ia + len(fixed)


# ---------- ③ 买票期间的主动卡静默 / 短信合并 / 交接只出一条 ----------
@pytest.fixture
def quiet(on, monkeypatch):
    policy(on, "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")
    at(on, monkeypatch, 15)
    return on


def _pid(app, item):
    return app.db.one("SELECT presentation_id FROM proactive_exits WHERE item_id=?", (item["item_id"],))["presentation_id"]


def _card(app, **kw):
    base = dict(exit="notice", seen="从 Cursor 里发现的事", did="做到只差最后一步", button=("", "ack"), topic="清理残留", kind="goal", origin="ingest:agent.cursor")
    base.update(kw)
    return app.proactive_exits.post(**base)


def _buy(on, monkeypatch):
    ph = _phone(on, monkeypatch, {"买票": _hang})
    _fast(monkeypatch, start=600.0)
    return ph


async def test_unrelated_proactive_cards_are_held_while_a_purchase_is_live_and_flushed_after(quiet, monkeypatch):
    on = quiet
    _buy(on, monkeypatch)
    out = await use(on)(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "买票", "intent": "buy"})
    run = phone_use._by_id(out["run_id"])
    assert phone_tasks.purchase_live(on)
    held = _card(on)
    row = on.db.one("SELECT presentation_id, held_reason FROM proactive_exits WHERE item_id=?", (held["item_id"],))
    assert row["presentation_id"] is None and row["held_reason"]  # 存着、没弹
    related = _card(on, origin="event:com.tencent.mm:L", topic="微信里的事", kind="event:message", seen="L 说周五走")
    assert _pid(on, related)  # 和买票有关的来源照常弹
    goal_loop = _card(on, origin="goal_loop", goal_id="goal_x", topic="目标一圈")
    assert _pid(on, goal_loop) is None
    await phone_use.stop(on, run, "用户停止")
    await drain()
    assert await until(lambda: _pid(on, held) is not None and _pid(on, goal_loop) is not None, n=1500)  # 买完（任务收尾）就放出来


async def test_readonly_or_non_buy_phone_tasks_do_not_hold_cards(quiet, monkeypatch):
    on = quiet
    _buy(on, monkeypatch)
    await use(on)(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "买票", "intent": "buy", "readonly": True})
    assert not phone_tasks.purchase_live(on)
    assert _pid(on, _card(on))


def _sms(source, package, obs, body="【程付通】验证码 123456"):
    t = time.time()
    return {"source": source, "package": package, "cls": "message", "conversation": "95188", "actor": "95188", "body": body, "text": body,
            "obs_id": obs, "observed_at": t, "created_at": t, "app": "短信" if package else None}


def _triggers(app):
    return app.db.all("SELECT * FROM proactive_triggers WHERE kind='event'")


def test_both_sms_channels_make_one_trigger(quiet):
    ev = quiet.proactive.events
    a, b = _sms("android.notifications", "com.android.mms", "obs_a"), _sms("android.sms", None, "obs_b")
    assert proactive_events.event_fields(a)["origin"] == proactive_events.event_fields(b)["origin"]
    ev.on_event(a)
    ev.on_event(b)
    rows = _triggers(quiet)
    assert len(rows) == 1 and json.loads(rows[0]["payload"]).get("count") == 1  # 另一路同一句不再记一次


def test_same_channel_repeat_is_not_dropped(quiet):
    ev = quiet.proactive.events
    ev.on_event(_sms("android.sms", None, "obs_a"))
    ev.on_event(_sms("android.sms", None, "obs_b"))  # 同一路连着两条一样的话：他真的收到了两条，并进同一个触发
    rows = _triggers(quiet)
    assert len(rows) == 1 and json.loads(rows[0]["payload"]).get("count") == 2


async def test_handover_notice_is_not_sent_twice_while_the_chat_turn_is_telling_him(on, monkeypatch):
    _buy(on, monkeypatch)
    sent = []
    monkeypatch.setattr(on.session_store, "emit_bot_message", lambda *a, **kw: sent.append(kw.get("source")))
    run = await _run(on, "买票")
    monkeypatch.setattr(phone_use, "_chat_will_tell", lambda app, sid: True)
    phone_use._card(on, run, "这一步要你自己输验证码", [("好了", "handed_back"), ("不做了", "stop")], "handover", "ask1")
    assert sent == []  # 聊天回合正在说，不再另发手机来源的通知
    monkeypatch.setattr(phone_use, "_chat_will_tell", lambda app, sid: False)
    phone_use._card(on, run, "这一步要你自己输验证码", [("好了", "handed_back"), ("不做了", "stop")], "handover", "ask2")
    assert sent == ["phone"]  # 没人在说（他不在 / 没有回合在跑）：照常通知


# ---------- ④ 同类摄入同时在办上限 ----------
def test_ingest_batches_are_released_two_at_a_time(gate):
    first = [gate.request("ingest", f"i{i}", f"摄入{i}", rank="idle") for i in range(5)]
    assert first == [True, True, False, False, False]  # 总数上限还有富余，卡住它的是同类上限
    assert gate.tickets["i2"].reason == "kind"
    gate.release("i0")
    assert gate.request("ingest", "i3", "摄入3", rank="idle") is True  # 空出一个同类名额：后面的接上（卡在同类上限的 i2 不挡别人）
    assert gate.request("ingest", "i2", "摄入2", rank="idle") is False and gate.tickets["i2"].reason == "kind"
    assert gate.request("loop", "g1", "目标", rank="routine") is True  # 别的类不被它拦
