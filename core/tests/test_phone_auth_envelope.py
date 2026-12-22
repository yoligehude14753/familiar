# 手机子任务的授权信封（设计 R1-授权参数 §五 / §六）：用户点名的那一趟车 / 那一天 / 那个时段成为结构化对象，
# 跟着 phone_runs.params 走（派单 → 落库 → 重启接回 → 续做带走），strict 时屏幕与它对不上（或根本没读到）就不提交、不出卡、
# 也不许用一句话绕过去；用户没点名（不填 ticket）时存量行为一个字不变。
# 跑：core/.venv/bin/python -m pytest tests/test_phone_auth_envelope.py -x -q（工作目录 core/）
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import auth_envelope, phone_pay, phone_tasks, phone_use
from test_phone_pay import Driver, PKG, cards, on, reader, wait_cards  # noqa: F401  on 是 fixture（假手机节点 + 假读页）

GOAL = "改签到 G1974，12月6日 09:12 那一班；没有这班就停，不换车次"
TICKET = {"code": "G1974", "date": "2026-12-06", "after": "09:12", "before": "09:12"}

# 假手机停在「确认改签」页，屏上是下午那一班（用户点名的是 09:12 的 G1974）
TICKET_AFTERNOON = [
    ("@e1", "Text", "确认改签", 500, 40),
    ("@e2", "Text", "G1234", 300, 120),
    ("@e3", "Text", "12月6日 15:40 开", 300, 150),
    ("@e4", "Text", "二等座", 300, 180),
    ("@e5", "Text", "¥553", 900, 210),
    ("@e9", "Button", "提交订单", 850, 950),
]
TRIP_AFTERNOON = {"code": "G1234", "date": "12月6日 周六", "from": "北京南 15:40", "to": "上海虹桥 20:02", "seat": "二等", "people": ["张三"]}
PAGE_AFTERNOON = {"kind": "checkout", "total": "553", "pay_button": "提交订单", "charges_now": None,
                  "trip": TRIP_AFTERNOON,
                  "items": [{"name": "G1234 二等", "spec": "张三", "qty": 1, "subtotal": "553", "checked": True, "wanted": True}]}
PAGE_NO_TRIP = {"kind": "checkout", "total": "553", "pay_button": "提交订单", "charges_now": None,
                "items": [{"name": "G1234 二等", "spec": "张三", "qty": 1, "subtotal": "553", "checked": True, "wanted": True}]}
# 这一屏只有标题和按钮：读页没读到车次、日期、时段（「读不到」不是「对得上」）
TICKET_BLANK = [("@e1", "Text", "确认改签", 500, 40), ("@e9", "Button", "提交订单", 850, 950)]


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果（看得见的对话派出去这一轮就结束另见 test_phone_tasks）。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


def _submit(d, els=None, key="k1", **extra):
    return d.tap(els or TICKET_AFTERNOON, "@e9", "提交订单", key=key, risk="outbound", **extra)


def _model_ctx(run_id: str, text: str) -> ToolContext:
    """父 Agent 代答那一轮的 ctx：没有用户来源章（交回 / 唤醒）。"""
    return ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL,
                       turn={"input_source": {"origin": "agent"}})


def _user_ctx(text: str) -> ToolContext:
    """用户本人在聊天里打的那句话：带用户来源章与原文。"""
    return ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL,
                       turn={"input_source": {"origin": "user"}, "user_text": text})


# ---------- 纯函数：原话 → 信封 ----------
def test_envelope_from_text_normalizes_code_date_and_window():
    env = auth_envelope.AuthEnvelope.from_text("改签到 g1974，12月6日 09:12，没有这班就停")
    assert env is not None and env.trip_code == "G1974"          # 车次大写
    assert env.depart_date == "12-06"                            # 日期走 pay_facts.dates_in 同一套归一
    assert env.window == ("09:12", "09:12")                      # 两头相等 = 精确班次
    assert env.strict is True
    assert auth_envelope.AuthEnvelope.from_text("帮我在手机上看看订单") is None  # 没点名车次 / 日期 / 时段：没有信封


def test_envelope_from_args_needs_a_ticket_never_guesses_from_goal():
    """授权只认结构化 ticket：goal 里写了车次也不自己抠（「不要 G1974」这种句子会被当成授权）。"""
    assert auth_envelope.AuthEnvelope.from_args({"goal": GOAL, "app_hint": "美团"}) is None
    env = auth_envelope.AuthEnvelope.from_args({"goal": GOAL, "app_hint": "美团", "ticket": TICKET, "passengers": ["张三"]})
    assert env is not None and env.trip_code == "G1974" and env.depart_date == "12-06" and env.passengers == ("张三",)
    assert auth_envelope.AuthEnvelope.from_args({"ticket": dict(TICKET, strict=False)}).strict is False
    # 只填了乘车人（没点名那一趟）不成信封：乘车人对不上仍走原来的「付款卡标红、不自动放行」，不升级成不提交
    assert auth_envelope.AuthEnvelope.from_args({"passengers": ["张三"], "app_hint": "铁路12306"}) is None
    assert phone_pay.task_fields({"passengers": ["张三"]}) == {"passengers": ["张三"]}


def test_envelope_round_trips_through_params():
    env = auth_envelope.AuthEnvelope.from_args({"ticket": TICKET, "app_hint": "美团"})
    back = auth_envelope.AuthEnvelope.from_params({"auth": env.to_params()})
    assert back == env and back.to_params() == env.to_params()
    assert auth_envelope.AuthEnvelope.from_params({"auth": {"app_hint": "美团"}}) is None  # 只有 App 名不算授权
    assert auth_envelope.AuthEnvelope.from_params({}) is None


def test_mismatch_says_which_field_differs():
    env = auth_envelope.AuthEnvelope.from_args({"ticket": TICKET})
    state, diffs = env.cross_check(auth_envelope.AuthEnvelope.observed(PAGE_AFTERNOON, "G1234 12月6日 15:40 开"))
    assert state == "mismatch" and {d["field"] for d in diffs} == {"trip_code", "window"}
    # 屏上就是点名的那班：一致
    same = {"trip": {"code": "G1974", "date": "12月6日", "from": "北京南 09:12", "seat": "二等", "people": []}}
    assert env.cross_check(auth_envelope.AuthEnvelope.observed(same, ""))[0] == "ok"
    # 读不到不等于对得上：票页上没读到车次 / 日期 / 时段 → unread
    assert env.cross_check(auth_envelope.AuthEnvelope.observed(PAGE_NO_TRIP, "确认改签 二等座 提交订单"))[0] == "unread"
    # 这一页根本不是票（购物车、收银台）：车次那几项没得比，不拦（只比金额上限）
    assert env.cross_check(auth_envelope.AuthEnvelope.observed({"total_minor": 1650}, "购物车 合计 ¥16.5 去结算"))[0] == "ok"


# ---------- 重放：选了下午车次 → 下一次调用不发 submit ----------
async def test_afternoon_train_never_submits(on):
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)
    out = await _submit(d)

    assert out["allowed"] is False and out["decision"] == "auth_mismatch" and out["stop"] is True
    assert "G1974" in out["message"] and "G1234" in out["message"]
    assert any(x["field"] == "trip_code" for x in out["diff"]) and out["auth"]["trip_code"] == "G1974"
    assert cards(on, d.run_id) == []                     # 一张卡都没有：用户拿不到「点确认」的入口
    assert phone_use._by_id(d.run_id).stopped_by == "auth"

    # 手机照协议重发同一个动作（新 approve_key）：仍然不提交，也不再出卡 / 不再读页出结论
    again = await d.r.call("phone.task.approve",
                           {"run_token": d.tok, "risk": "outbound", "label": "提交订单", "app": PKG, "app_name": "12306",
                            "approve_key": "k2", "action": {"type": "tap", "ref": "@e9", "label": "提交订单"}}, d.c)
    assert again["allowed"] is False and again["decision"] in ("voided", "auth_mismatch")
    assert len([c for c in on.nodes.calls if c[1] == "phone.task"]) == 1  # 派发只有最初那一次


async def test_reply_cannot_talk_around_the_envelope(on):
    """父 Agent 的「点确认改签」这句话进不了手机（reply 进手机前过同一个信封）。"""
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)
    await d.see(TICKET_AFTERNOON, {"action": "tap", "ref": "@e9", "label": "提交订单"})
    run = phone_use._by_id(d.run_id)
    before = len(run.inbox.said)

    out = await on.tools.get("phone.use").handler(on, _model_ctx(d.run_id, "点确认改签"),
                                                  {"action": "reply", "run_id": d.run_id, "text": "点确认改签"})
    assert out["code"] == "auth_mismatch" and len(run.inbox.said) == before
    assert "G1974" in out["error"] and "G1234" in out["message"]
    assert any(x["field"] == "trip_code" for x in out["diff"])


async def test_reply_from_the_user_revises_the_envelope(on):
    """用户本人说「换这一班」：改信封（并落库），不算绕过；之后按新的授权比对。"""
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)
    await d.see(TICKET_AFTERNOON, {"action": "tap", "ref": "@e9", "label": "提交订单"})
    said = "改成 G1234，12月6日 15:40"
    out = await on.tools.get("phone.use").handler(on, _user_ctx(said), {"action": "reply", "run_id": d.run_id, "text": said})

    assert out.get("code") != "auth_mismatch" and out["receipt"] == "accepted"
    saved = json.loads(phone_tasks.lookup(on, d.run_id)["params"])["auth"]
    assert saved["trip_code"] == "G1234" and saved["window"] == ["15:40", "15:40"]


async def test_model_cannot_widen_the_envelope_by_saying_new_params(on):
    """不是用户本人说的话里带新车次：不放宽信封，也不交给手机。"""
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)
    await d.see(TICKET_AFTERNOON, {"action": "tap", "ref": "@e9", "label": "提交订单"})
    run = phone_use._by_id(d.run_id)
    before = list(run.params["auth"].items())

    out = await on.tools.get("phone.use").handler(on, _model_ctx(d.run_id, "换 G1234 15:40"),
                                                  {"action": "reply", "run_id": d.run_id, "text": "换 G1234 15:40"})
    assert out["code"] == "auth_mismatch" and list(run.params["auth"].items()) == before


# ---------- 重启 / 续做：信封活得比回合长 ----------
async def test_envelope_survives_restart_and_continue(on):
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)

    # 落库：phone_runs.params 里就是信封（重启接回凭它）
    row = phone_tasks.lookup(on, d.run_id)
    saved = json.loads(row["params"])["auth"]
    assert saved["trip_code"] == "G1974" and saved["depart_date"] == "12-06" and saved["window"] == ["09:12", "09:12"]
    env = auth_envelope.AuthEnvelope.from_params({"auth": saved})
    assert env is not None and env.trip_code == "G1974" and env.window == ("09:12", "09:12")

    # 续做：goal 被改写成「接着做…」，信封照旧被带走、不被新 goal 覆盖
    run = phone_use._by_id(d.run_id)
    more = phone_use._continue_goal(on, run, {"outcome": "failed", "message": "到了步数上限 30 步，还没做完", "steps": 30})
    assert more and "接着做" in more
    assert auth_envelope.AuthEnvelope.from_params({**run.params, "goal": more}).trip_code == "G1974"


async def test_envelope_save_keeps_the_step_ledger_and_core_only_keys(on):
    """信封落库只覆盖这一份信封：账上 params 里别处增量维护的键（_runtime 步数账 / _tier / _context）原样留着。

    run.params 是**下发给手机的那一份**（_revive 已把 _tier / _context / _runtime 取走），拿它整列写回就把步数账擦掉了：
    手机端跑到一半的动作重启后显示成「没进度」。这里造一份「账上有、内存里没有」的 params 复现那条回归。
    """
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start(GOAL, ticket=TICKET)
    before = json.loads(phone_tasks.lookup(on, d.run_id)["params"])
    assert "_tier" in before and "_context" in before  # 派单时记下的档 / 上下文（只给 Core 读）
    phone_tasks.update_runtime(on, d.run_id, {"steps_used": 17, "segments": 2})

    run = phone_use._by_id(d.run_id)
    assert "_runtime" not in run.params and "_tier" not in run.params  # 内存这份里本来就没有它们
    run.params["auth"] = auth_envelope.AuthEnvelope.from_args(
        {"ticket": {**TICKET, "code": "G1234", "after": "15:40", "before": "15:40"}}).to_params()
    auth_envelope.save(on, run)

    after = json.loads(phone_tasks.lookup(on, d.run_id)["params"])
    assert after["auth"]["trip_code"] == "G1234"                       # 本次真正要改的键写进去了
    assert after["_runtime"]["steps_used"] == 17                       # 步数账没被擦
    assert after["_runtime"]["segments"] == 2
    assert after["_tier"] == before["_tier"] and after["_context"] == before["_context"]
    assert after["goal"] == before["goal"]                            # 别的键原样保留


# ---------- 没点名车次 / 日期 / 时段：存量行为一个字不变 ----------
async def test_no_ticket_no_gate(on):
    on.llm.responder = reader(PAGE_AFTERNOON)
    d = await Driver(on).start("在12306提交这一单")
    assert "auth" not in json.loads(phone_tasks.lookup(on, d.run_id)["params"])

    task = asyncio.ensure_future(_submit(d))
    (row,) = await wait_cards(on, d.run_id)  # 照旧出卡
    on.sentinel.decide(row["approval_id"], "allow_once")
    out = await asyncio.wait_for(task, 3)
    assert out["allowed"] is True                       # 没有授权参数就不拦
    await d.end({"ok": True, "outcome": "done", "answer": "提交了"})


# ---------- 读不到 ≠ 对得上 ----------
async def test_unread_trip_blocks_in_strict_mode(on):
    on.llm.responder = reader(PAGE_NO_TRIP)  # 读页没读到车次 / 日期
    d = await Driver(on).start(GOAL, ticket=TICKET)
    out = await _submit(d, TICKET_BLANK)
    assert out["allowed"] is False and out["decision"] == "auth_mismatch" and out["reason"] == "unread"
    assert cards(on, d.run_id) == []


async def test_unread_trip_passes_when_not_strict(on):
    on.llm.responder = reader(PAGE_NO_TRIP)
    d = await Driver(on).start(GOAL, ticket={**TICKET, "strict": False})  # 用户明确说「读不到就照现在这页办」
    task = asyncio.ensure_future(_submit(d, TICKET_BLANK))
    (row,) = await wait_cards(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    await d.end({"ok": True, "outcome": "done", "answer": "提交了"})
