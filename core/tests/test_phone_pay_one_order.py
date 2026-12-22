# 一单只问一次（MEITUAN-RUN-1824 复盘，2026-11-11 18:24–18:32 那一轮「重新下单买水」）：
# 线上那一轮 4 次 phone.use 出了 10 张卡（9 张买水 + 12306 只读查订单 2 张，其中有 1 张两次批准）。这里用那几屏回放（屏幕文字照真机截图与操作器读回的原文，
# 地址、收货人、店名、品牌换成通用的），断言：只在确认订单页出一张卡（金额是合计 ¥16.5，不是划线的总价 ¥24），之后订单列表「待付款」标签、
# 「付款」「去支付」、收银台换支付方式、免密付款、跳到支付宝收银台的付款都不再出卡；12306 只读查订单的「待支付」「已支付」不出卡。
# 跑：uv run pytest tests/test_phone_pay_one_order.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

import pytest

from pam.phone import pay_facts as pf
from pam.phone import phone_pay, phone_use
from pam.base.tool_api import ToolContext
from test_phone_pay import PKG, Driver, cards, no_recard, on  # noqa: F401  on / no_recard 是 fixture

ALIPAY = "com.eg.android.AlipayGphone"

# 确认订单页（18:24 run 1 的 goal 里操作器读回的原文）
CONFIRM = [("@e1", "Text", "某某小区2号楼 0216 放门口", 400, 110), ("@e2", "Text", "张 先生 138****0000", 400, 140),
           ("@e3", "Text", "立即送出 大约21:05送达", 400, 180), ("@e4", "Text", "好水送到家（甲站） 共1件 约18.9kg", 400, 220),
           ("@e5", "Text", "某牌饮用水18.9L/桶装水 单桶空桶需要押金", 450, 280), ("@e6", "Text", "¥15.5", 900, 280),
           ("@e7", "Text", "不支持7天无理由退货", 300, 320), ("@e8", "Text", "x1", 900, 320), ("@e9", "Text", "打包费 ¥1", 300, 400),
           ("@e10", "Text", "总价 ￥24", 300, 700), ("@e11", "Text", "合计 ¥16.5", 200, 950), ("@e12", "Text", "已优惠 ¥7.5", 400, 950),
           ("@e13", "Button", "找人付", 600, 950), ("@e14", "Button", "极速支付", 750, 950), ("@e15", "Button", "普通支付", 900, 950)]
# 收银台（真机截图）：大字金额不带「订单金额」字样，下面一行是月付立减的说明
CASHIER = [("@e1", "Text", "订单", 500, 30), ("@e2", "Text", "订单详情", 900, 30), ("@e3", "Text", "交易剩余时间 14:54", 500, 70),
           ("@e4", "Text", "¥16.5", 500, 110), ("@e5", "Text", "月付省钱0.04 元，含优惠立减等", 500, 140),
           ("@e21", "Text", "美团月付 (先消费后还款) 已设优先", 300, 270), ("@e22", "Text", "-¥0.04", 850, 270),
           ("@e23", "Text", "某某银行信用卡 (0001)", 300, 490), ("@e24", "Text", "支付宝支付", 300, 690), ("@e25", "Text", "微信支付", 300, 750),
           ("@e55", "Button", "免密交易", 500, 955)]
CASHIER_CARD = [e if e[0] != "@e4" else ("@e4", "Text", "¥16.50", 500, 110) for e in CASHIER if e[0] != "@e5"]  # 选了银行卡：没有月付立减
# 订单列表（「我的」→「待付款」）和订单详情：没有截图留下，按 App 知识里的版式写
ORDERS = [("@e40", "Tab", "全部", 100, 150), ("@e45", "Tab", "待付款", 250, 150), ("@e46", "Tab", "待收货/使用", 420, 150),
          ("@e26", "Text", "好水送到家（甲站）", 300, 260), ("@e30", "Text", "待付款", 850, 260),
          ("@e31", "Text", "某牌饮用水18.9L/桶装水 单桶空桶需要押金", 450, 320), ("@e32", "Text", "需付款 ¥16.5", 850, 380), ("@e27", "Button", "付款", 850, 440)]
DETAIL = [("@e1", "Text", "等待支付", 500, 80), ("@e2", "Text", "好水送到家（甲站）", 300, 200),
          ("@e3", "Text", "某牌饮用水18.9L/桶装水 单桶空桶需要押金", 450, 260), ("@e4", "Text", "需付款 ¥16.5", 800, 600), ("@e11", "Button", "去支付", 850, 950)]
ALIPAY_PAY = [("@e1", "Text", "¥16.50", 500, 200), ("@e2", "Text", "订单信息 美团订单", 500, 300), ("@e3", "Text", "付款方式 余额", 500, 400),
              ("@e4", "Button", "付款", 500, 890)]
PAID = [("@e1", "Text", "交易成功 ¥16.46", 500, 290), ("@e2", "Text", "已计入【美团月付】账单，点击查看详情", 500, 340),
        ("@e3", "Text", "交易剩余时间 11:12", 500, 110), ("@e4", "Text", "待付款 (元)", 200, 520), ("@e5", "Button", "完成", 500, 955)]


def _text(els):
    return phone_pay.rows(phone_use_screen(els))


def phone_use_screen(els):
    return "\n".join(f'{r} {role} "{n}" ({x},{y})' for r, role, n, x, y in els)


# ---------- 读页 ----------
def test_amount_takes_total_not_the_struck_price():
    f = pf.parse(_text(CONFIRM))
    assert f.page_amount_minor == 1650  # 没有读页模型时只是校验线索；「合计 ¥16.5」，不是划线的「总价 ￥24」
    assert f.shop is None and f.address is None and f.items == []  # 店名、地址、商品不按版式读，只来自读页模型


@pytest.mark.parametrize("big", ["¥16.46", "订单金额 ¥16.46", "交易金额 16.46 元"])
def test_cashier_amount_is_read(big):
    els = [e if e[0] != "@e4" else ("@e4", "Text", big, 500, 110) for e in CASHIER]
    assert pf.parse(_text(els)).page_amount_minor == 1646


def test_bare_price_outside_a_cashier_is_not_an_amount():
    assert pf.amount("某牌饮用水\n¥15.5\n去结算") is None


def test_tidy_drops_shop_line_and_service_note():
    page = phone_pay.tidy({"shop": "好水送到家（甲站）", "address": "月付省钱0.04 元，含优惠立减等",
                           "items": [{"name": "好水送到家（甲站） 共1件 约18.9kg"}, {"name": "不支持7天无理由退货", "qty": 1},
                                     {"name": "某牌饮用水18.9L/桶装水 单桶空桶需要押金"}]})
    assert [x["name"] for x in page["items"]] == ["某牌饮用水18.9L/桶装水 单桶空桶需要押金"]


@pytest.mark.parametrize("a,b,same", [(1650, 1646, False), (1650, 1650, True), (1650, 1651, False), (1650, 1750, False),
                                      (100000, 104000, False), (100000, 106000, False), (1650, None, False), (None, None, True)])
def test_amount_is_exact_equality(a, b, same):
    assert phone_pay.same_amount(a, b) is same


# ---------- 回放：一单一张卡 ----------
async def tap(d, els, ref, label, app=PKG, key=None):
    await d.see(els, {"action": "tap", "ref": ref, "label": label})
    return await d.r.call("phone.task.approve", {"action": {"type": "tap", "label": label}, "run_token": d.tok, "risk": "money", "label": label, "app": app,
                                                 "app_name": "支付宝" if app == ALIPAY else "美团", "approve_key": key or f"k{d.step}"}, d.c)


async def card_then_allow(on, d, els, ref, label):
    task = asyncio.ensure_future(tap(d, els, ref, label))
    for _ in range(300):
        if rows := [r for r in cards(on, d.run_id) if r["status"] == "pending"]:
            break
        await asyncio.sleep(0.01)
    assert len(rows) == 1
    on.sentinel.decide(rows[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    return on.sentinel.view(rows[0])["card"]






async def test_amount_changed_still_asks(on):
    d = await Driver(on).start()
    await card_then_allow(on, d, CONFIRM, "@e15", "普通支付")
    els = [e if e[0] != "@e4" else ("@e4", "Text", "¥26.50", 500, 110) for e in CASHIER]
    out = await tap(d, els, "@e55", "免密交易")
    # 2026-11-19 金额只提醒：金额变了不再因金额停下；但这一屏是收银台、读不出商品，「读不出买什么」那道闸（不是金额）照旧不点、不出没有商品的卡
    assert out["allowed"] is False and len(cards(on)) == 1
    assert "changed" not in [x["decision"] for x in phone_pay.state(phone_use._by_id(d.run_id)).decisions]


async def test_unapproved_cashier_is_never_tapped_on_its_own(on):
    """没批准过：收银台「免密交易」不会因为是收银台就放过去（收银台上没有商品，不出没有商品的卡，交给用户）。"""
    d = await Driver(on).start()
    out = await tap(d, CASHIER, "@e55", "免密交易")
    assert out["allowed"] is False and cards(on) == []


async def test_read_only_task_gets_no_card(on):
    """12306 只读查订单：「待支付」「已支付」是标签，不是付款；只读任务真走到付款按钮也不出卡，第一次退回、第二次停下。"""
    d = Driver(on)
    out = await on.tools.get("phone.use").handler(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL),
                                                  {"action": "run", "goal": "打开铁路12306，查这两趟车的订单状态，只读", "app_hint": "铁路12306",
                                                   "constraints": ["不下单", "不付款"], "readonly": True, "intent": "browse"})
    d.run_id = out["run_id"]
    d.tok = next(r.token for r in phone_use.RUNS.values() if r.run_id == d.run_id)
    d.step = 0
    tabs = [("@e1", "Tab", "待支付", 89, 178), ("@e2", "Tab", "已支付", 266, 178)]
    assert (await tap(d, tabs, "@e1", "待支付"))["decision"] == "not_payment"
    assert (await tap(d, tabs, "@e2", "已支付"))["decision"] == "not_payment"
    page = [("@e1", "Text", "D17 北京→杭州 二等座", 400, 200), ("@e2", "Text", "待支付 ¥403", 800, 260), ("@e3", "Button", "立即支付", 850, 950)]
    out = await tap(d, page, "@e3", "立即支付")
    assert out["allowed"] is False and not out.get("stop") and "只读" in out["feedback"]
    out = await tap(d, page, "@e3", "立即支付", key="again")
    assert out["stop"] is True and cards(on) == []


async def test_stopped_at_an_approved_cashier_tells_the_model_to_finish(on):
    """批过的一单停在收银台交回（操作器以为不能付）：结果的 next 让模型接着付完，不叫用户自己付。"""
    d = await Driver(on).start()
    await card_then_allow(on, d, CONFIRM, "@e15", "普通支付")
    await d.end({"ok": True, "outcome": "done", "answer": "已到支付页"})
    d = await Driver(on).start("在美团看一下支付页")
    await d.see(CASHIER, {"action": "done", "answer": "停在支付页，订单金额 ¥16.46"})
    res = await d.end({"ok": True, "outcome": "done", "answer": "停在支付页，订单金额 ¥16.46，未付款"})
    assert "付款卡" in res.get("next", "") and "用户确认" in res["next"]
