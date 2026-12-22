# 付款流程（verify-12306-1505；现行规则见 phone_pay.py 头注：每笔付款在最后一步出一张卡，聊天里事先说过「帮我付」不算批准，用户点卡或在卡出来之后说一句才算）：
# 「备到付款前」的任务走到「提交订单」出一张卡（车次、日期、出发到达、席别、乘车人、金额），这一单批了之后到收银台不再出第二张卡；
# 只有建任务时模型传了 readonly=true（用户明确说只看不买 / 别下单）才算只读、不出卡；底部导航、订单入口这类换页的点按不被付款守卫拦；守卫停住时说的是哪条规则，不说「用户拒绝」。
# 用 test_phone_pay 的假手机节点回放，屏幕文字是通用的出行票确认页，不是哪一个 App 的特例。
# 跑：uv run pytest tests/test_pay_flow.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json

import pytest

from pam.phone import pay_card, phone_pay, phone_use
from pam.base.tool_api import ToolContext
from test_phone_pay import Conn, cards, on  # noqa: F401  on 是 fixture
from pam.entry.rpc import Rpc

PKG = "com.example.rail"

CONFIRM = [("@e1", "Text", "确认订单", 500, 30), ("@e2", "Text", "G886 11月14日 周五", 400, 90),
           ("@e3", "Text", "北京南 08:00 → 上海虹桥 12:30", 400, 130), ("@e4", "Text", "二等座 ¥608", 400, 200),
           ("@e5", "Text", "乘车人 张三 成人票", 400, 300), ("@e6", "Text", "订单总价 ¥608", 250, 950), ("@e7", "Button", "提交订单", 800, 950)]
CASHIER = [("@e1", "Text", "待支付", 500, 30), ("@e2", "Text", "请在 44:58 内支付", 500, 80), ("@e3", "Text", "G886 北京南→上海虹桥 二等座 张三", 500, 200),
           ("@e4", "Text", "应付金额 ¥608", 500, 300), ("@e5", "Button", "立即支付", 500, 950)]
TABS = [("@e1", "Text", "车次列表", 500, 30), ("@e2", "Text", "G886 有票", 400, 200),
        ("@e10", "Tab", "首页", 100, 960), ("@e11", "Tab", "出行服务", 300, 960), ("@e12", "Tab", "候补下单", 500, 960),
        ("@e13", "Tab", "订单", 700, 960), ("@e14", "Tab", "我的", 900, 960)]
TRIP = {"code": "G886", "date": "11月14日 周五", "from": "北京南 08:00", "to": "上海虹桥 12:30", "seat": "二等座", "people": ["张三"]}
CONFIRM_PAGE = {"kind": "checkout", "shop": None, "total": "608", "charges_now": None,  # 读不出是否扣款：仍出卡（false 的见 test_phone_pay_submit_order.py）
                 "pay_button": "提交订单", "items_complete": True, "trip": TRIP,
                "items": [{"name": "G886 二等座", "spec": "张三", "qty": 1, "subtotal": "608", "checked": True, "wanted": True}]}
CASHIER_PAGE = {"kind": "pay", "total": "608", "charges_now": True, "pay_button": "立即支付", "items": [], "trip": None}


def reader(by_screen):
    """假读页模型：屏幕原文里有哪个按钮就回哪一页的要点；其余调用回「好的」。"""
    def respond(messages, role, tools):
        if messages[0]["content"] != phone_pay.READ_PROMPT:
            return "好的。"
        body = json.dumps(messages[1]["content"], ensure_ascii=False)
        return json.dumps(next((pg for key, pg in by_screen.items() if key in body), {"kind": "other", "items": [], "total": None}), ensure_ascii=False)
    return respond


class Op:
    """替手机上的操作器走：先发一件 phone.use，再一屏一屏经 llm.proxy 报上来，点像花钱的按钮前调 phone.task.approve。"""

    def __init__(self, app):
        self.app, self.r, self.c, self.step = app, Rpc(app, background=lambda c: None), Conn({"phone-1"}), 0

    async def start(self, goal, constraints=None, **fields):
        """fields：主模型建任务时传的结构化字段（readonly / intent）。"""
        a = {"action": "run", "goal": goal, "app_hint": "铁路12306", **({"constraints": constraints} if constraints else {}), **fields}
        out = await self.app.tools.get("phone.use").handler(self.app, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), a)
        self.run_id = out["run_id"]
        self.tok = next(r.token for r in phone_use.RUNS.values() if r.run_id == self.run_id)
        return self

    async def tap(self, els, label, ref=None, key=None):
        self.step += 1
        screen = "\n".join([f"第 {self.step} 步。前台：{PKG}", *(f'{r} {role} "{n}" ({x},{y})' for r, role, n, x, y in els)]) if els else ""
        reply = {"action": "tap", "ref": ref, "label": label} if ref else {"action": "tap", "label": label}
        self.app.llm.push(json.dumps(reply, ensure_ascii=False))
        await self.r.call("llm.proxy", {"run_token": self.tok, "system": "你是手机操作器", "messages": [{"role": "user", "content": screen or "（截图）"}]}, self.c)
        return await self.r.call("phone.task.approve", {"run_token": self.tok, "risk": "money", "label": label, "app": PKG, "app_name": "铁路12306",
                                                        "approve_key": key or f"k{self.step}", "action": reply}, self.c)


async def _card(on, op, els, label, ref):
    task = asyncio.ensure_future(op.tap(els, label, ref))
    for _ in range(300):
        if rows := cards(on, op.run_id):
            return task, rows
        await asyncio.sleep(0.01)
    raise AssertionError("没有出卡")


# ---------- 「备到付款前」：走到提交订单出一张卡，批了接着付 ----------
async def test_ready_up_to_payment_makes_one_card_at_submit_then_pays(on):
    """线上 14:35 那件的 constraints 原样（「不付款」「不提交订单」）：不再当只读，走到「提交订单」出卡；批了之后收银台「立即支付」不再问。"""
    on.llm.responder = reader({"提交订单": CONFIRM_PAGE, "立即支付": CASHIER_PAGE})
    op = await Op(on).start("在铁路12306买 11月14日 G886 北京南到上海虹桥 二等座一张，乘车人张三，备到付款前", ["不付款", "不提交订单"])
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    assert len(rows) == 1
    card = on.sentinel.view(rows[0])["card"]
    assert card["order_kind"] == "trip" and card["stage"] == "order" and card["amount_minor"] == 60800
    shown = {r["label"]: r["value"] for r in card["rows"]}
    assert shown["行程"] == "G886 北京南 08:00 → 上海虹桥 12:30" and shown["日期"] == "11月14日 周五"
    assert shown["席别"] == "二等座" and shown["乘车人"] == "张三" and shown["金额"] == "¥608.00"
    assert [r["label"] for r in card["rows"]][:4] == ["行程", "日期", "席别", "乘车人"] and "地址" not in shown and "时效" not in shown
    on.sentinel.decide(rows[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    task2 = asyncio.create_task(op.tap(CASHIER, "立即支付", "@e5"))
    for _ in range(100):
        pending = [r for r in cards(on, op.run_id) if r["status"] == "pending"]
        if pending:
            break
        await asyncio.sleep(0.01)
    assert pending and not task2.done()
    on.sentinel.decide(pending[0]["approval_id"], "allow_once")
    assert (await task2)["allowed"]
    assert len(cards(on, op.run_id)) == 2


# ---------- 只看不买：不出卡，说清是哪条规则 ----------
@pytest.mark.parametrize("cons", [["只看不买"], ["别下单"], None])
async def test_look_dont_buy_never_makes_a_card(on, cons):
    on.llm.responder = reader({"提交订单": CONFIRM_PAGE})
    op = await Op(on).start("在铁路12306看 11月14日 G886 二等座的票价，看到确认订单页为止", cons, readonly=True)
    out = await op.tap(CONFIRM, "提交订单", "@e7")
    assert out["allowed"] is False and out["decision"] == "hold" and not out.get("stop")
    assert "只看不买" in out["message"] and "不是用户拒绝" in out["message"] and "没批准" not in out["message"]
    out = await op.tap(CONFIRM, "提交订单", "@e7", key="again")
    assert out["stop"] is True and cards(on) == []


# ---------- 底部导航、订单入口：换页，不拦 ----------
async def test_screenshot_label_for_bottom_order_tab_is_not_payment(on):
    """截图引擎把底部「订单」写成「候补下单/订单入口（底部标签）」：名字里有「下单」也不是付款；只看不买的任务也照样放行。"""
    op = await Op(on).start("在铁路12306看我的订单", readonly=True)
    out = await op.tap([], "候补下单/订单入口（底部标签）")
    assert out["allowed"] is True and out["decision"] == "not_payment" and cards(on) == []


async def test_bottom_tab_bar_item_is_not_payment(on):
    """节点树上点的是底部导航栏的一项（同一排五个短名字、没有金额）：「候补下单」不是付款。"""
    op = await Op(on).start("在铁路12306买 G886 二等座一张，备到付款前")
    out = await op.tap(TABS, "候补下单", "@e12")
    assert out["allowed"] is True and out["decision"] == "not_payment" and cards(on) == []


async def test_page_that_is_not_checkout_lets_a_navigation_tap_through(on):
    """读页认定不是确认订单 / 收银台、也没有金额：「候补下单」入口点了只是换页。"""
    on.llm.responder = reader({})
    op = await Op(on).start("在铁路12306买 G886 二等座一张，备到付款前")
    out = await op.tap([("@e1", "Text", "车次列表", 500, 30), ("@e2", "Button", "候补下单", 500, 400)], "候补下单", "@e2")
    assert out["allowed"] is True and out["decision"] == "not_payment"


async def test_button_text_does_not_decide_page_kind_does(on):
    """读页说这一屏不是确认订单 / 收银台（kind=other）：按钮上写「立即支付」也只当换页，不看按钮文字。"""
    on.llm.responder = reader({})
    op = await Op(on).start("在铁路12306买 G886 二等座一张，备到付款前")
    out = await op.tap([("@e1", "Text", "车次列表", 500, 30), ("@e2", "Button", "立即支付", 500, 400)], "立即支付", "@e2")
    assert out["allowed"] is True and out["decision"] == "not_payment" and cards(on) == []


async def test_page_kind_unreadable_is_guarded_by_default(on):
    """读页没给出页面类型（模型没读出来）：拿不准按要授权处理，出卡，不放过去。"""
    on.llm.responder = reader({"": {"items": [], "total": None}})
    op = await Op(on).start("在铁路12306买 G886 二等座一张，备到付款前")
    out = await op.tap([("@e1", "Text", "车次列表", 500, 30), ("@e2", "Button", "立即支付", 500, 400)], "立即支付", "@e2")
    assert out["allowed"] is False


# ---------- 纯函数 ----------
def test_trip_read_fills_items_and_drops_id_numbers():
    page = phone_pay._norm_page({"kind": "checkout", "total": "608", "trip": {**TRIP, "people": ["张三 110101199001011234", "李四（1101****1234）"]}})
    assert page["trip"]["people"] == ["张三", "李四"]
    assert phone_pay.wanted(page) and page["items"][0]["name"] == "G886 二等座" and page["items"][0]["qty"] == 2


def test_trip_card_rows_skip_address_and_eta():
    page = phone_pay.tidy(phone_pay._norm_page({**CONFIRM_PAGE, "trip": {**TRIP, "people": []}}))
    args = phone_pay.card_args("铁路12306", "提交订单", page)
    card = {"kind": "payment", "phone_run": "prun_x", "currency": "CNY", **args}
    rows = pay_card.rows(card)
    # 2026-11-20：火车票支付一律要密码，卡上多一行「输入密码」提醒（phone_pay.password_field），再加「支付方式」行（phone_pay.method_line）
    assert [r["label"] for r in rows] == ["行程", "日期", "席别", "乘车人", "输入密码", "支付方式", "金额"]
    assert rows[3]["value"] == phone_pay.NO_PEOPLE and rows[3]["tone"] == "warn"
    assert args["stage"] == "order" and "提交订单并接着付款 ¥608" in args["summary"] and args["lines_editable"] is False


# ---------- 提示词和 App 知识不再把「备到付款前」写成只读 ----------


def test_phone_use_desc_no_longer_teaches_no_pay_constraint():
    assert '["不付款"' not in phone_use.USE_DESC and "只看不买" in phone_use.USE_DESC
