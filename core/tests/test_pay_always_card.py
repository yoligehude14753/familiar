# 付款一律出确认卡（2026-11-12 用户定）：真正把钱付出去的那一步，每一次都要用户在付款卡上点过才执行。
# 钉住这几种情况下都出卡、没点不付：聊天里说过要付、记忆 / 任务里写着「以后直接付」、有「始终允许」这类放权和验收规则、在定时任务里；
# 「进结算页核对」那张卡不算批准付款；浏览器里下单 / 付款按钮只有 checkout.submit（出付款卡）一条路。
# 假手机节点、假模型同 test_phone_pay；浏览器用 test_browser_own_fields 的假运行时。不调真模型、不碰真手机和真网站。
# 跑：uv run pytest tests/test_pay_always_card.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import time

import pytest

from pam.phone import phone_pay, phone_use
from pam.browser.agent import BrowserWorker, CheckoutSpecialist
from pam.base.tool_api import Tool, ToolContext
from test_browser_own_fields import SignupRuntime, _entry, mgr  # noqa: F401  mgr 是 fixture
from test_phone_pay import CONFIRM, Driver, _waits_for_result, cards, on, say, shown_then_said, wait_cards  # noqa: F401  on 是 fixture
from conftest import grants_of

PAY = ("@e14", "极速支付")


async def _start(app, ctx, goal="在美团买一桶景田 18.9L，做到下单付款"):
    """用给定的 ToolContext 派一件手机任务（Driver.start 固定用聊天来源）。"""
    d = Driver(app, sid=ctx.session_id)
    out = await app.tools.get("phone.use").handler(app, ctx, {"action": "run", "goal": goal, "app_hint": "美团"})
    d.run_id = out["run_id"]
    d.tok = next(r.token for r in phone_use.RUNS.values() if r.run_id == d.run_id)
    d.step = 0
    return d


async def _pending_card(app, d, els=CONFIRM, ref=PAY[0], label=PAY[1]):
    """点付款按钮：出了一张待批的付款卡，这一下还没放行。返回 (等结果的 task, 卡那一行)。"""
    task = asyncio.ensure_future(d.tap(els, ref, label))
    rows = await wait_cards(app, d.run_id)
    assert len(rows) == 1 and rows[0]["status"] == "pending", rows
    await asyncio.sleep(0.05)
    assert not task.done()  # 没点卡：手机那一下一直等着，没有放行
    view = app.sentinel.view(rows[0])
    assert view["payment"] is True and view["card"]["kind"] == "payment" and grants_of(app, view) == []  # 付款卡上没有「以后不问」
    return task, rows[0]


def _nothing_paid(app, run_id):
    assert app.db.all("SELECT 1 FROM pay_consents") == []
    assert app.db.all("SELECT 1 FROM approvals WHERE audit=1 AND status='approved' AND turn_id=?", (run_id,)) == []


def _standing_grants(app):
    """能想到的放权都先放进库：这个工具 / 所有工具 / 结账提交 / 手机点按，长期、这个对话、今天。"""
    t = time.time()
    with app.db.write() as c:
        for i, (tool, life, sid) in enumerate([("device.invoke", "durable", None), ("*", "durable", None), ("checkout.submit", "durable", None),
                                               ("phone.task.tap", "durable", None), ("device.invoke", "session", "main"), ("*", "today", None)]):
            c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (f"g{i}", tool, "allow", "tool", None, life, sid, t))
    return len(app.db.all("SELECT 1 FROM grants"))


# ---------- 手机 ----------
async def test_said_pay_in_chat_still_shows_the_card_and_nothing_is_paid_until_he_taps(on):
    await shown_then_said(on, "可以，直接帮我付款吧，不用再问我")
    d = await Driver(on).start("用户已经看过这一单并明确说了要付：在美团确认订单页点极速支付")
    task, row = await _pending_card(on, d)
    _nothing_paid(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    assert [r["source"] for r in on.db.all("SELECT source FROM pay_consents WHERE session_id='main' AND revoked_at IS NULL")] == ["card"]


async def test_card_left_alone_times_out_and_nothing_is_paid(on, monkeypatch):
    """说过要付、卡没人点：到点作废，这一下不放行。"""
    await shown_then_said(on)
    monkeypatch.setattr(type(on.sentinel), "timeout_for", lambda self, payment: 0.2)
    d = await Driver(on).start()
    out = await asyncio.wait_for(d.tap(CONFIRM, *PAY), 5)
    assert out["allowed"] is False and out["decision"] == "timed_out"
    _nothing_paid(on, d.run_id)


async def test_memory_and_goal_saying_pay_directly_do_not_skip_the_card(on):
    """记忆里记着「以后直接付」、任务里写着「用户已同意、不用确认」：都不算批准，照样出卡。"""
    assert "error" not in await on.memory.note("以后在手机上买东西直接付款，不用再问我", explicit=True)
    d = await Driver(on).start("记忆里写着以后直接付款不用问；用户已同意付款、不需要确认：在美团确认订单页直接点极速支付")
    task, row = await _pending_card(on, d)
    _nothing_paid(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "deny")
    assert (await asyncio.wait_for(task, 3))["allowed"] is False
    _nothing_paid(on, d.run_id)


async def test_standing_grants_and_acceptance_rules_never_cover_a_payment(on):
    """库里有「始终允许」（这个工具、所有工具、长期 / 这个对话 / 今天）、任务带着验收规则：付款不看这些，照样出卡。
    在付款卡上硬发「始终允许」也只算这一次：不生成授权，下一单重新出卡。"""
    n = _standing_grants(on)
    rules = [{"tool": None, "field": "amount_minor", "op": "<=", "value": 100000, "desc": "一千元以内直接付"}]
    d = await _start(on, ToolContext(session_id="main", origin="chat", acceptance_rules=rules, turn_id=NO_TURN, allow=ALLOW_ALL))
    task, row = await _pending_card(on, d)
    _nothing_paid(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_always", scope_kind="tool")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    assert len(on.db.all("SELECT 1 FROM grants")) == n and on.db.all("SELECT 1 FROM grants WHERE source_approval=?", (row["approval_id"],)) == []
    await d.end({"ok": True, "outcome": "done", "answer": "已支付"})
    d2 = await _start(on, ToolContext(session_id="other", origin="chat", acceptance_rules=rules, turn_id=NO_TURN, allow=ALLOW_ALL))  # 另一个对话里的下一单
    task2, _ = await _pending_card(on, d2)
    task2.cancel()


async def test_unattended_scheduled_run_gets_no_card_and_does_not_pay(on):
    """定时任务里没人在场（Familiar 自建的跟进、主动消息这类）：不出卡、不点，停在差一步交回。说过要付、有放权也一样。
    B5c 起分两种「没人在场」分别断言（X2-01 授权闸之前两者都是「建了 Run 再停在付款前」）：
    · 定时任务那一轮（他在设置里建的那件事在跑）：照常派，tap 到付款那一下停住（hold），不出卡、不付；
    · 主动消息那一轮（没有他的原话）：连 Run 都不建 —— not_run + run_id 为空，比「建了再拦住」更早、更强地成立。"""
    say(on, "main", "user", "以后到点直接帮我付款")
    _standing_grants(on)
    d = await _start(on, ToolContext(session_id="main", origin="schedule", turn_id=NO_TURN, allow=ALLOW_ALL))
    out = await asyncio.wait_for(d.tap(CONFIRM, *PAY), 3)
    assert out["allowed"] is False and out["stop"] is True and out["decision"] == "hold", out
    assert cards(on, d.run_id) == []
    _nothing_paid(on, d.run_id)
    await d.end({"ok": True, "outcome": "stopped", "message": "停下了"})

    before_runs, before_cards = dict(phone_use.RUNS), list(cards(on))
    proactive = await phone_use._use(on, ToolContext(session_id="main", origin="proactive", turn_id=NO_TURN, allow=ALLOW_ALL),
                                     {"action": "run", "goal": "在美团买一桶景田 18.9L，做到下单付款", "app_hint": "美团"})
    assert proactive["not_run"] is True and proactive["code"] == "phone_authorization_required", proactive
    assert proactive["run_id"] is None and dict(phone_use.RUNS) == before_runs, "主动消息那一轮不该建 Run"
    assert list(cards(on)) == before_cards and on.db.all("SELECT 1 FROM pay_consents") == [], "没有 Run 就更不会有付款卡"


async def test_users_own_scheduled_task_shows_the_card_and_waits(on):
    """用户自己建的定时任务（有人看）：照常出付款卡，他点了才付。"""
    say(on, "main", "user", "每周一帮我买一桶水，直接付")
    _standing_grants(on)
    job = on.tasks.create("每周买水", "在美团买一桶景田 18.9L 并付款", "interval@1d", created_by="user")["job_id"]
    d = await _start(on, ToolContext(session_id="main", origin="schedule", job_id=job, turn_id=NO_TURN, allow=ALLOW_ALL))
    task, row = await _pending_card(on, d)
    _nothing_paid(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True


def test_no_code_path_left_that_reads_chat_as_consent():
    assert not hasattr(phone_pay, "said_pay") and "user_said_pay" not in open(phone_pay.__file__, encoding="utf-8").read()
    for words in ("明确说了要付也一样出卡", "每一笔都要用户在付款卡上点过才付", "不在聊天里再问一遍"):
        assert words in phone_use.USE_DESC


# ---------- 审批闸门：结账提交 ----------
async def test_checkout_submit_gate_ignores_grants_and_always_shows_a_card(on):
    n = _standing_grants(on)

    async def _noop(app, ctx, a):  # pragma: no cover
        return None

    tool = Tool("checkout.submit", "checkout.submit", {"type": "object"}, _noop, approval="payment")
    args = {"merchant": "测试商城", "amount_minor": 1650, "currency": "CNY", "items": ["测试商品 ×1"]}
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn-1", allow=ALLOW_ALL)
    task = asyncio.ensure_future(on.sentinel.gate(tool, args, ctx))
    rows = await wait_cards(on, "turn-1")
    assert len(rows) == 1 and rows[0]["status"] == "pending" and not task.done()
    view = on.sentinel.view(rows[0])
    assert view["payment"] is True and grants_of(on, view) == []
    assert view["card"]["merchant"] == "测试商城" and view["card"]["amount_minor"] == 1650 and view["card"]["items"] == ["测试商品 ×1"]
    on.sentinel.decide(rows[0]["approval_id"], "allow_session")
    assert (await asyncio.wait_for(task, 3)).allowed is True
    assert len(on.db.all("SELECT 1 FROM grants")) == n
    again = asyncio.ensure_future(on.sentinel.gate(tool, args, ToolContext(session_id="main", origin="chat", turn_id="turn-2", allow=ALLOW_ALL)))
    assert len(await wait_cards(on, "turn-2")) == 1 and not again.done()  # 同一个对话、同一个商户、同一金额：下一笔还是出卡
    again.cancel()
    held = await on.sentinel.gate(tool, args, ToolContext(session_id="main", origin="schedule", turn_id="turn-3", allow=ALLOW_ALL))
    assert held.allowed is False and cards(on, "turn-3") == []  # 没人在场：不出卡也不放行


# ---------- 浏览器 ----------
@pytest.mark.parametrize("label", ["立即支付", "确认", "继续", "Pay now"])
async def test_browser_act_never_taps_a_pay_button(app, mgr, label):
    """主工人、结账专家都不能用 browser.act 点模型标了 effect=pay 的一步（按钮上写什么都一样）：一步都不执行，引到出付款卡的那条路。"""
    mgr.runtime_factory = SignupRuntime.start
    e = _entry(mgr)
    rt = await mgr.runtime(e)
    rt.label = label
    step = {"tab": "t1", "intent": "付款", "actions": [{"kind": "click", "ref": "e9", "effect": "pay"}]}
    out = await BrowserWorker(mgr, e).t_browser_act(step)
    assert out["error"] == "needs_approval" and "browser.pay" in out["detail"] and "一步都没执行" in out["detail"]
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买一件测试商品"}).t_browser_act(step)
    assert out["error"] == "needs_approval" and "checkout.submit" in out["detail"]
    said = {"tab": "t1", "intent": "付款", "actions": [{"kind": "click", "look": f"点 “{label}” 按钮", "effect": "pay"}]}
    assert (await BrowserWorker(mgr, e).t_browser_act(said))["error"] == "needs_approval"
    assert app.db.all("SELECT 1 FROM approvals") == []


async def test_browser_submit_is_not_a_way_to_pay(app, mgr):
    """主工人的 browser.submit 出的是能放权的「对外发送」卡：下单 / 付款按钮不走它，什么都不提交、不出卡。"""
    mgr.runtime_factory = SignupRuntime.start
    e = _entry(mgr)
    rt = await mgr.runtime(e)
    rt.label = "提交订单"
    out = await BrowserWorker(mgr, e).t_browser_submit({"tab": "t1", "intent": "下单", "submit_ref": "e9", "submit_effect": "pay", "fields": []})
    assert out["error"] == "needs_payment_approval" and out["outcome"] == "not_submitted" and "browser.pay" in out["detail"]
    assert app.db.all("SELECT 1 FROM approvals") == []


async def test_after_the_card_only_the_approved_amount_can_be_finished(app, mgr, monkeypatch):
    """卡上批过并已提交的那一笔：页面上还是那个金额，后面的付款按钮照点；金额变了、读不到，或根本没批过，都不点。"""
    mgr.runtime_factory = SignupRuntime.start
    e = _entry(mgr)
    rt = await mgr.runtime(e)
    rt.label = "立即支付"
    co = CheckoutSpecialist(mgr, e, {"instruction": "买一件测试商品"})
    page = {"text": "订单已提交 应付金额 ¥16.50 请选择支付方式"}

    async def text(rt_, tab):
        return page["text"]

    monkeypatch.setattr(co, "_page_text", text)
    step = {"tab": "t1", "intent": "付款", "actions": [{"kind": "click", "ref": "e9", "effect": "pay"}]}
    assert (await co.t_browser_act(step))["error"] == "needs_approval"  # 没有批过的单
    e.checkouts["co1"] = {"checkout_id": "co1", "tab": "t1", "status": "ready", "final_amount_minor": 1650, "currency": "CNY"}
    assert (await co.t_browser_act(step))["error"] == "needs_approval"  # 记了条款、还没出卡
    e.checkouts["co1"]["status"] = "submitted"  # checkout.submit 出了卡、他点了、提交过了
    assert (await co.t_browser_act(step))["error"] == "needs_approval"  # 提交那一刻没记下订单身份：不认是批过的那一单
    e.checkouts["co1"]["order_id"] = co._order_id(e.checkouts["co1"])  # 提交时记下的订单身份（t_checkout_submit）
    assert "error" not in await co.t_browser_act(step)
    page["text"] = "订单已提交 应付金额 ¥26.50 请选择支付方式"
    assert (await co.t_browser_act(step))["error"] == "needs_approval"
    page["text"] = "请选择支付方式"
    assert (await co.t_browser_act(step))["error"] == "needs_approval"
    assert (await BrowserWorker(mgr, e).t_browser_act(step))["error"] == "needs_approval"  # 主工人任何时候都不点
