# 同一订单同一时刻只有一个手机任务在处理、支付倒计时当硬资源（11-20 携程 G1063：占座 20 分钟，a6f8 / bd86 / 3d4e / dca 等 8 个任务在同一单上先后交叉：
# 核实被改成付款、付款里找不到单、另一个任务拿旧信息要「重新订一张 G1063」，倒计时被耗光）。
# 用假手机（test_phone_center 的 Phone）按目标跑脚本，订单账（pay_orders）里先记下读到的那一单，再看后来的任务怎么调度：
# 并入在处理它的任务 / 排队等它 / 付款让核实让路 / 派发前按订单现状重新校验 / 离到期不足阈值主动提醒。纯函数（倒计时、订单指代）在文件最前。
# 跑：uv run pytest tests/test_phone_order_flow.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import time

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import pay_facts, phone_center, phone_pay, phone_use

from test_phone_center import NEW, Phone, done, on, rpc, until, use  # noqa: F401  on 是 fixture

TRIP = {"code": "G1063", "date": "11月21日 周六", "from": "北京南 09:28", "to": "天津南 10:02", "seat": "二等", "people": ["示例乘客"]}
CTRIP = "ctrip.test"


def page(left=None, kind="pay", paid=None, trip=TRIP, total=6400):
    return {"kind": kind, "shop": None, "items": [{"name": "G1063 二等", "spec": "示例乘客", "qty": 1, "subtotal_minor": total, "checked": None, "wanted": None}],
            "trip": trip, "total_minor": total, "paid": paid, "pay_left_s": left, "read_by": "model", "unsure": []}


def seed(on, run, **kw):
    """这个任务读到了订单页：和 phone_pay.read_page 读到后记账是同一个入口。"""
    return phone_pay._upsert_order(on, run, CTRIP, page(**kw))


class Gate:
    """假手机的脚本：挂着，直到测试放行；记下每个任务收到的目标。"""

    def __init__(self):
        self.ev, self.goals = {}, {}

    def script(self, name):
        async def run(ph, params):
            self.goals[name] = params["goal"]
            await self.ev.setdefault(name, asyncio.Event()).wait()
            return done("好了")
        return run

    def release(self, name):
        self.ev.setdefault(name, asyncio.Event()).set()


def _phone(on, monkeypatch, scripts, parallel=None):
    ph = Phone(rpc(on), scripts, cmds=NEW, parallel=parallel)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    return ph


async def go(on, sid, goal, **kw):
    out = await use(on)(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal, **kw})
    return out, (phone_use._by_id(out["run_id"]) if out.get("run_id") else None)


@pytest.fixture(autouse=True)
def _no_stale_reminders():
    for _, t in phone_pay._REMIND.values():
        t.cancel()
    phone_pay._REMIND.clear()
    yield
    for _, t in phone_pay._REMIND.values():
        t.cancel()
    phone_pay._REMIND.clear()


def one_at_a_time():
    return {"sdk": 35, "low_ram": False, "user_max": 1, "exclusive": False, "pausable": True}


# ---------- 纯函数 ----------
@pytest.mark.parametrize("text,secs", [("支付剩余 07分23秒", 443), ("交易剩余时间 14:54", 894), ("支付剩余时间 1:02:03", 3723), ("请在 20 分钟内完成支付", 1200),
                                       ("剩余支付时间 14分50秒", 890), ("还剩 05:12", 312), ("占座成功", None), ("¥64", None)])
def test_countdown_is_read_from_the_fixed_formats(text, secs):
    assert pay_facts.countdown_s(text) == secs


def test_order_is_named_by_trip_not_by_which_task_read_it():
    a, b = page(left=100), page(left=50, kind="checkout", total=None)
    assert phone_pay.order_key(a) == phone_pay.order_key(b) != ""  # 确认订单页和订单详情页（有的写不出金额）是同一单
    assert phone_pay.order_key(page(trip={**TRIP, "code": "G748"})) != phone_pay.order_key(a)
    assert phone_pay.order_key(page(trip={**TRIP, "date": "11月22日"})) != phone_pay.order_key(a)


@pytest.mark.parametrize("goal,hit", [("订一张火车票 G1063 2026-11-21", True), ("订一张火车票 G1063 2026-11-23", False), ("回详情页点去支付付 ¥64", True),
                                      ("付 ¥99", False), ("订 G748 回程", False), ("核实 g1063 的订单状态", True)])
def test_a_task_mentions_the_recorded_order(goal, hit):
    facts = {**page(left=100), "order_key": "k"}
    assert pay_facts.mentions(facts, goal, status_pending=True) is hit


def test_same_train_other_passenger_is_another_order():
    assert pay_facts.people_clash(["张三"], ["李四"]) and not pay_facts.people_clash(["张三"], ["张三", "李四"]) and not pay_facts.people_clash([], ["李四"])


# ---------- 根因 2：同一订单同一时刻只有一个任务 ----------
async def test_new_task_on_the_same_order_joins_the_running_one_instead_of_opening_another(on, monkeypatch):
    """3d4e：付款任务在处理 G1063 这一单时，聊天又派「订一张火车票 G1063」：并进正在做的付款任务，不再另开一个（也就没有第二个任务去点下单）。"""
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay"), "订一张": g.script("book")})
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=600)
    out, again = await go(on, "main", "订一张火车票 G1063 2026-11-21")
    assert "note_merged" in out and out["run_id"] == pay.run_id and again is pay
    await asyncio.sleep(0.3)
    assert len(phone_use.RUNS) == 1 and set(g.goals) == {"pay"}  # 手机上只有付款任务一个
    assert any("订一张火车票" in s for s in pay.inbox.steers + pay.inbox.taken)  # 话进了它的收件箱，下一次调模型前交给操作器
    g.release("pay")


async def test_readonly_check_does_not_open_a_task_while_a_payment_task_is_counting_down(on, monkeypatch):
    """35dd / bd86：倒计时在走、付款任务在处理时，「只读核实」不另开一个去占手机、点页面：回付款任务的现状，付款优先。"""
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay"), "核实": g.script("check")})
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=600)
    out, chk = await go(on, "main", "只读核实 G1063 订单的支付状态", readonly=True)
    assert "note_merged" in out and "付款优先" in out["note_merged"] and chk is pay
    await asyncio.sleep(0.3)
    assert len(phone_use.RUNS) == 1 and set(g.goals) == {"pay"}
    g.release("pay")


async def test_same_order_from_another_conversation_queues_even_when_the_app_is_not_recognized(on, monkeypatch):
    """3d4e 和 35dd 同时在同一单上动，是因为后者没认出 App、不按 App 排队：同一订单由订单身份保证只有一个在做，和 App 认没认出来无关。"""
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay"), "继续处理": g.script("go")})
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=600)
    _, other = await go(on, "ses_b", "继续处理 G1063 11月21日 这一单")
    assert other.order_key == pay.order_key
    assert other.phase == phone_center.QUEUED and "go" not in g.goals
    g.release("pay")
    assert await until(lambda: "go" in g.goals)  # 前一个收尾，轮到它
    g.release("go")


async def test_two_payment_tasks_never_tap_the_same_order_at_the_same_time(on, monkeypatch):
    """两个任务都读到了这一单、先读到的在处理：后来的在付款按钮前不点，停下交回（防两个任务在同一单上交叉点付款）。"""
    g = Gate()
    _phone(on, monkeypatch, {"甲": g.script("a"), "乙": g.script("b")})
    _, a = await go(on, "main", "甲 付款")
    _, b = await go(on, "ses_b", "乙 付款")
    assert a.phase == b.phase == phone_center.RUNNING  # 开始时都不知道是哪一单
    seed(on, a, left=600)
    seed(on, b, left=590)
    st = phone_pay.state(b)
    v = phone_pay._order_guard(on, b, st, page(left=590), "普通支付", CTRIP, "携程")
    assert v is not None and v.kind == "busy" and v.stop and a.run_id in v.message
    assert phone_pay._order_guard(on, a, phone_pay.state(a), page(left=600), "普通支付", CTRIP, "携程") is None  # 先读到的那个照常
    g.release("a"), g.release("b")


# ---------- 根因 3：倒计时是硬资源 ----------
async def test_payment_pauses_a_running_check_on_the_same_order(on, monkeypatch):
    """付款优先：只读核实占着这一单时，付款任务来了不排在它后面等，让核实暂停（手机上停在下一步之前，页面留着），付完再接着核实。"""
    g = Gate()
    ph = _phone(on, monkeypatch, {"核实": g.script("check"), "去支付": g.script("pay")})
    _, chk = await go(on, "ses_b", "只读核实订单状态", readonly=True)
    seed(on, chk, left=600)
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    assert pay.urgency == 1 and chk.urgency == 0
    assert pay.phase == phone_center.RUNNING and await until(lambda: chk.run_id in ph.paused) and chk.phase == phone_center.PAUSED
    g.release("pay"), g.release("check")


async def test_queue_order_puts_the_payment_before_older_checks(on, monkeypatch):
    """排队里：倒计时在走的付款排在更早排队的只读核实前面（不按先来后到）。"""
    g = Gate()
    _phone(on, monkeypatch, {"霸占": g.script("x"), "核实": g.script("check"), "去支付": g.script("pay")}, parallel=one_at_a_time())
    _, x = await go(on, "main", "霸占手机的别的事")
    _, src = await go(on, "ses_src", "霸占 读订单", readonly=True)
    seed(on, src, left=600)  # 订单账里有这一单
    _, chk = await go(on, "ses_b", "只读核实 订单状态 G1063", readonly=True)
    _, pay = await go(on, "ses_c", "回详情页点去支付付 ¥64")
    assert chk.phase == pay.phase == phone_center.QUEUED and pay.urgency == 1
    g.release("x")
    assert await until(lambda: pay.phase == phone_center.RUNNING) and chk.phase == phone_center.QUEUED
    g.release("pay"), g.release("check")


async def test_deadline_near_reminds_the_user(on, monkeypatch):
    """离到期不足阈值还没付：主动在对话里提醒。"""
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay")})
    sent = []
    monkeypatch.setattr(on.session_store, "post_agent_message", lambda sid, text, meta=None: sent.append((sid, text, meta)) or "m1")
    monkeypatch.setattr(phone_pay, "_pol", lambda k, d: 10_000 if k == "pay_remind_s" else d)  # 阈值大于剩余时间：马上提醒
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=120)
    assert await until(lambda: sent)
    assert "还没付" in sent[0][1] and "G1063" in sent[0][1] and sent[0][2]["runtime"] == "pay_deadline"
    g.release("pay")


async def test_reminder_is_not_sent_for_an_order_that_got_paid(on, monkeypatch):
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay")})
    sent = []
    monkeypatch.setattr(on.session_store, "post_agent_message", lambda sid, text, meta=None: sent.append(text) or "m1")
    monkeypatch.setattr(phone_pay, "_pol", lambda k, d: 0.5 if k == "pay_remind_s" else d)
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=1)  # 约 0.5 秒后到提醒点
    seed(on, pay, left=1, paid=True)  # 读到已付：账里这一单已付
    await asyncio.sleep(0.9)
    assert not sent
    g.release("pay")


async def test_reminder_waits_until_the_threshold(on, monkeypatch):
    g = Gate()
    _phone(on, monkeypatch, {"去支付": g.script("pay")})
    sent = []
    monkeypatch.setattr(on.session_store, "post_agent_message", lambda sid, text, meta=None: sent.append(text) or "m1")
    _, pay = await go(on, "main", "携程 回详情页点去支付付 ¥64", app_hint="携程")
    seed(on, pay, left=1200)  # 20 分钟占座，默认阈值 5 分钟：现在不提醒
    await asyncio.sleep(0.2)
    assert not sent and phone_pay._REMIND[pay.order_key][1].done() is False
    phone_pay._REMIND[pay.order_key][1].cancel()
    g.release("pay")


# ---------- 排着的任务基于旧信息派发：派发前按订单现状重新校验 ----------
async def test_queued_task_is_checked_against_the_order_before_it_is_sent(on, monkeypatch):
    """3d4e：排队时订单还不存在，排到时这一单已经占座在倒计时：发给手机的目标末尾写明订单现状（别重新下单、剩余时间），不照旧信息派。"""
    g = Gate()
    _phone(on, monkeypatch, {"霸占": g.script("x"), "订一张": g.script("book")}, parallel=one_at_a_time())
    _, x = await go(on, "main", "霸占手机")
    _, book = await go(on, "ses_b", "订一张火车票 G1063 2026-11-21")
    assert book.phase == phone_center.QUEUED and not book.order_key  # 排队时账里还没有这一单
    seed(on, x, left=700)  # 前一件把订单下出来了
    g.release("x")
    assert await until(lambda: "book" in g.goals)
    assert "已经存在、还没付" in g.goals["book"] and "不要重新下单" in g.goals["book"] and "支付剩余约" in g.goals["book"]
    g.release("book")


async def test_queued_task_on_an_already_paid_order_is_not_sent(on, monkeypatch):
    """排队期间这一单已经付了：排到时不再派手机任务（再核实 / 再付 / 再下单都是照旧信息做事），结果说明订单现状。"""
    g = Gate()
    ph = _phone(on, monkeypatch, {"霸占": g.script("x"), "继续处理": g.script("go")}, parallel=one_at_a_time())
    _, x = await go(on, "main", "霸占手机")
    _, later = await go(on, "ses_b", "继续处理 G1063 11月21日 这一单")
    seed(on, x, left=300, paid=True)
    g.release("x")
    assert await until(lambda: later.terminal)
    assert later.result["outcome"] == "infeasible" and "已经是已付" in later.result["message"]
    assert "go" not in g.goals and len(ph.sent("phone.task")) == 1


async def test_queued_task_after_the_countdown_ran_out_is_told_the_seat_may_be_gone(on, monkeypatch):
    g = Gate()
    _phone(on, monkeypatch, {"霸占": g.script("x"), "继续处理": g.script("go")}, parallel=one_at_a_time())
    _, x = await go(on, "main", "霸占手机")
    _, later = await go(on, "ses_b", "继续处理 G1063 11月21日 这一单")
    seed(on, x, left=0)
    await asyncio.sleep(0.05)
    g.release("x")
    assert await until(lambda: later.terminal or "go" in g.goals)
    assert "go" in g.goals, (later.phase, later.result)
    assert "订单可能已被取消" in g.goals["go"] and "已经存在、还没付" not in g.goals["go"]
    g.release("go")


def test_order_identity_in_the_ledger_has_no_source_task():
    # 账里的订单身份不带来源任务：两个任务读到同一单是同一个键（pay_facts.order_identity 的 source 为空）
    assert pay_facts.order_identity("", ["G1063", "11-21"], None) == pay_facts.order_identity("", ["G1063", "11-21"], None, "")
    assert pay_facts.order_identity("", ["G1063", "11-21"], None, "prun_a") != pay_facts.order_identity("", ["G1063", "11-21"], None)
